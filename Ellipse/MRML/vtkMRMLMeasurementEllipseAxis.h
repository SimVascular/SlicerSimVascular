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

==============================================================================*/

#ifndef __vtkMRMLMeasurementEllipseAxis_h
#define __vtkMRMLMeasurementEllipseAxis_h

// MRML includes
#include <vtkMRMLMeasurement.h>

#include "vtkSlicerEllipseModuleMRMLExport.h"

/// \brief Measurement class calculating one of a vtkMRMLMarkupsEllipseNode's two
/// conjugate semi-diameter lengths (distance from the center control point, index 0,
/// to the AxisControlPointIndex control point - 1 or 2). Mirrors
/// vtkMRMLMeasurementCircleRadius/vtkMRMLMeasurementShape::ComputeSphere()'s radius
/// branch (SlicerExtraMarkups) so the generic Markups measurement/label pipeline
/// populates the representation's inherited TextActor automatically.
class VTK_SLICER_ELLIPSE_MODULE_MRML_EXPORT vtkMRMLMeasurementEllipseAxis : public vtkMRMLMeasurement
{
public:
  static vtkMRMLMeasurementEllipseAxis* New();
  vtkTypeMacro(vtkMRMLMeasurementEllipseAxis, vtkMRMLMeasurement);
  void PrintSelf(ostream& os, vtkIndent indent) override;

  VTK_NEWINSTANCE
  vtkMRMLMeasurement* CreateInstance() const override
  {
    vtkMRMLMeasurementEllipseAxis* instance = vtkMRMLMeasurementEllipseAxis::New();
    instance->SetAxisControlPointIndex(this->AxisControlPointIndex);
    return instance;
  }

  /// Which control point (1 or 2) defines the axis this instance measures.
  vtkSetMacro(AxisControlPointIndex, int);
  vtkGetMacro(AxisControlPointIndex, int);

  /// Calculate the axis length of \sa InputMRMLNode (a vtkMRMLMarkupsEllipseNode) and
  /// store the result internally.
  void Compute() override;

protected:
  vtkMRMLMeasurementEllipseAxis();
  ~vtkMRMLMeasurementEllipseAxis() override;
  vtkMRMLMeasurementEllipseAxis(const vtkMRMLMeasurementEllipseAxis&);
  void operator=(const vtkMRMLMeasurementEllipseAxis&);

  int AxisControlPointIndex = 1;
};

#endif
