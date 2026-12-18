/*==============================================================================

  Copyright (c) The Intervention Centre
  Oslo University Hospital, Oslo, Norway. All Rights Reserved.

  See COPYRIGHT.txt
  or http://www.slicer.org/copyright/copyright.txt for details.

  Unless required by applicable law or agreed to in writing, software
  distributed under the License is distributed on an "AS IS" BASIS,
  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
  See the License for the specific language governing permissions and
  limitations under the License.

  This file was originally developed by Rafael Palomar (The Intervention Centre,
  Oslo University Hospital) and was supported by The Research Council of Norway
  through the ALive project (grant nr. 311393).

==============================================================================*/

#ifndef __vtkMRMLMarkupsCircleNode_h
#define __vtkMRMLMarkupsCircleNode_h

#include <vtkMRMLMarkupsNode.h>

#include "vtkSlicerCircleModuleMRMLExport.h"

/**
 * @class   vtkMRMLMarkupsCircleNode
 * @brief   Markups node defining a circle from 2 control points: center and a
 *          radius point. The circle's plane orientation is not determined by the
 *          control points alone and is stored separately as Normal (node coordinates),
 *          captured by vtkSlicerCircleWidget from the view the circle was placed in.
 */
//-----------------------------------------------------------------------------
class VTK_SLICER_CIRCLE_MODULE_MRML_EXPORT vtkMRMLMarkupsCircleNode : public vtkMRMLMarkupsNode
{
public:
  static vtkMRMLMarkupsCircleNode* New();
  vtkTypeMacro(vtkMRMLMarkupsCircleNode, vtkMRMLMarkupsNode);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  //--------------------------------------------------------------------------------
  // MRMLNode methods
  //--------------------------------------------------------------------------------
  const char* GetIcon() override { return ":/Icons/MarkupsGeneric.png"; }
  const char* GetAddIcon() override { return ":/Icons/MarkupsGenericMouseModePlace.png"; }
  const char* GetPlaceAddIcon() override { return ":/Icons/MarkupsGenericMouseModePlaceAdd.png"; }

  vtkMRMLNode* CreateNodeInstance() override;
  /// Get node XML tag name (like Volume, Model)
  const char* GetNodeTagName() override { return "MarkupsCircle"; }

  /// Get markup type internal name
  const char* GetMarkupType() override { return "Circle"; }

  /// Get markup short name
  std::string GetDefaultNodeNamePrefix() override { return vtkMRMLTr("vtkMRMLMarkupsCircleNode", "C"); }

  /// \sa vtkMRMLNode::CopyContent
  vtkMRMLCopyContentDefaultMacro(vtkMRMLMarkupsCircleNode);

  //--------------------------------------------------------------------------------
  // Circle geometry
  //--------------------------------------------------------------------------------

  /// Center of the circle (control point 0), in node coordinates.
  void GetCenter(double center[3]);
  /// Center of the circle (control point 0), in world coordinates.
  void GetCenterWorld(double center[3]);

  /// Radius of the circle, computed as the distance between the center and radius
  /// control points, in node coordinates.
  double GetRadius();
  /// Radius of the circle in world coordinates.
  double GetRadiusWorld();

  /// Normal of the plane the circle lies in, in node coordinates. Not derived from
  /// the control points (2 points do not determine a plane); set explicitly, typically
  /// captured from the view the circle was placed in.
  void GetNormal(double normal[3]);
  void SetNormal(const double normal[3]);
  void SetNormal(double x, double y, double z);

  /// Normal of the plane the circle lies in, in world coordinates.
  void GetNormalWorld(double normal[3]);
  void SetNormalWorld(const double normal[3]);

protected:
  vtkMRMLMarkupsCircleNode();
  ~vtkMRMLMarkupsCircleNode() override;
  vtkMRMLMarkupsCircleNode(const vtkMRMLMarkupsCircleNode&);
  void operator=(const vtkMRMLMarkupsCircleNode&);

  double Normal[3] = { 0.0, 0.0, 1.0 };

private:
};

#endif
